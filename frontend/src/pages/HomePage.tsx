import { Fragment, useEffect, useMemo, useRef, useState } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router-dom'
import ReactECharts from 'echarts-for-react'
import { fetchProductHome, pct } from '@/lib/productApi'
import { isInBandLow } from '@/lib/utils'
import { fetchSettingsDefaults } from '@/lib/api'
import { UpdatedAt } from '@/components/UpdatedAt'
import { DEFAULT_WINDOW, detailHref, parseMode, parseWindow } from '@/lib/modeUrl'
import { dateOnly } from '@/lib/dateLabel'
import { etfShortNames, verticalLabel } from '@/lib/etfShortName'

/** 后段：网格整体收益 ≤ 0（后端 tier=loss_reduced；旧缓存无 tier 时按数值判断） */
export function isLossReduced(r: any) {
  if (!r) return false
  if (r.tier) return r.tier === 'loss_reduced'
  return !(Number(r.full_account_return) > 0)
}

export function stepPct(v: number | null | undefined) {
  if (v == null || Number.isNaN(v)) return '—'
  return `${(v * 100).toFixed(1)}%`
}

const WINDOWS_DAILY = [
  { days: 30, label: '30天' },
  { days: 90, label: '90天' },
  { days: 365, label: '365天' },
]
const WINDOWS_INTRADAY = [
  { days: 7, label: '7天' },
  { days: 15, label: '15天' },
  { days: 20, label: '20天' },
]

export function HomePage() {
  const [sp, setSp] = useSearchParams()
  const navigate = useNavigate()
  const initialMode = parseMode(sp.get('mode'))
  const [mode, setMode] = useState<'daily' | 'intraday'>(initialMode)
  const [windowDays, setWindowDays] = useState(parseWindow(sp.get('w'), initialMode))
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [data, setData] = useState<any>(null)
  const [useSynthetic, setUseSynthetic] = useState(false)
  const [ready, setReady] = useState(false)
  const [elapsed, setElapsed] = useState(0)
  const pollCount = useRef(0)

  // 冷启动 / 换日 / 收盘后首次访问需要全量重算，给出计时与说明，避免以为卡死
  useEffect(() => {
    if (!loading) {
      setElapsed(0)
      return
    }
    const t0 = Date.now()
    const id = window.setInterval(() => setElapsed(Math.round((Date.now() - t0) / 1000)), 1000)
    return () => window.clearInterval(id)
  }, [loading])

  useEffect(() => {
    fetchSettingsDefaults()
      .then((d) => {
        setUseSynthetic(!d.fuyao_key_configured)
        setReady(true)
      })
      .catch(() => setReady(true))
  }, [])

  const windows = mode === 'daily' ? WINDOWS_DAILY : WINDOWS_INTRADAY

  const load = async (days = windowDays, synthetic = useSynthetic, m = mode, force = false) => {
    setLoading(true)
    setError(null)
    try {
      const r = await fetchProductHome({
        window_days: days,
        use_synthetic: synthetic,
        mode: m,
        minute_scale: 5,
        force_refresh: force,
      })
      if (!r.ok && r.error) throw new Error(r.error)
      setData(r)
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setLoading(false)
    }
  }

  // 先显示了旧快照、后台正在更新时：每 20 秒静默查一次（不弹加载态、不强制重算），更新完自动换成新结果
  useEffect(() => {
    if (!data?.refreshing) {
      pollCount.current = 0
      return
    }
    if (pollCount.current >= 45) return
    const id = window.setTimeout(async () => {
      pollCount.current += 1
      try {
        const r = await fetchProductHome({
          window_days: windowDays,
          use_synthetic: useSynthetic,
          mode,
          minute_scale: 5,
          force_refresh: false,
        })
        if (r.ok) setData(r)
      } catch {
        /* 静默：保留当前快照 */
      }
    }, 20000)
    return () => window.clearTimeout(id)
  }, [data, windowDays, useSynthetic, mode])

  useEffect(() => {
    const m = parseMode(sp.get('mode'))
    const w = parseWindow(sp.get('w'), m)
    if (m !== mode || w !== windowDays) {
      setMode(m)
      setWindowDays(w)
      if (ready) load(w, useSynthetic, m)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sp])

  useEffect(() => {
    if (!ready) return
    load(windowDays, useSynthetic, mode)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [ready])

  // 卡片内「日线稳健版 / 分时高频版」：写入网址，由上面的 sp 监听统一切换状态并加载；
  // 这样顶部「日线/分时」高亮同步，刷新后也保持所选模式。
  const switchMode = (m: 'daily' | 'intraday') => {
    if (m === mode) return
    const days = DEFAULT_WINDOW[m]
    setSp({ mode: m, w: String(days) })
  }

  const switchWindow = (days: number) => {
    if (days === windowDays) return
    setSp({ mode, w: String(days) })
  }

  const goDetail = (thscode: string) => navigate(detailHref(thscode, mode, windowDays))

  const ranking = useMemo(() => (data?.ranking || []).filter((x: any) => x.ok), [data])

  const chartOption = useMemo(() => {
    const rows = ranking
    return {
      grid: { left: 8, right: 8, top: 28, bottom: 56, containLabel: true },
      tooltip: {
        trigger: 'axis',
        backgroundColor: 'rgba(28,25,23,0.92)',
        borderWidth: 0,
        textStyle: { color: '#fff', fontSize: 12 },
        formatter: (params: any) => {
          const p = params?.[0]
          if (!p) return ''
          const row = rows[p.dataIndex]
          if (!row) return ''
          const tag = isLossReduced(row) ? '<br/><span style="color:#cbd5e1">减少亏损：比满仓持有亏得少，整体仍亏</span>' : ''
          const c = row.anchor_comparison?.center_anchor
          const cLine = c && c.ok ? `<br/>中枢锚点超额（参考） ${pct(c.alpha)}` : ''
          return `<b>${row.name}</b><br/>超额 Alpha（首日开盘主口径）${pct(row.alpha)}${cLine}<br/>网格 ${pct(row.full_account_return)} · 基准 ${pct(row.benchmark_return)}${tag}`
        },
      },
      xAxis: {
        type: 'category',
        // 简称 = 去掉「ETF」及基金公司，不截断；重名补基金公司；竖排（每字一行）
        data: etfShortNames(rows).map((s) => verticalLabel(s)),
        axisLabel: { interval: 0, rotate: 0, fontSize: 10, lineHeight: 12, color: '#78716c', margin: 6 },
        axisLine: { lineStyle: { color: '#e7e5e4' } },
        axisTick: { show: false },
      },
      yAxis: {
        type: 'value',
        axisLabel: { formatter: (v: number) => `${(v * 100).toFixed(0)}%`, color: '#a8a29e', fontSize: 10 },
        splitLine: { lineStyle: { color: '#f5f5f4', type: 'dashed' } },
      },
      series: [
        {
          type: 'bar',
          name: 'Alpha',
          data: rows.map((r: any) => ({
            value: r.alpha,
            itemStyle: {
              color: isLossReduced(r)
                ? '#cbd5e1'
                : r.alpha >= 0
                  ? { type: 'linear', x: 0, y: 0, x2: 0, y2: 1, colorStops: [{ offset: 0, color: '#fb923c' }, { offset: 1, color: '#ef4444' }] }
                  : '#fdba74',
              borderRadius: [6, 6, 0, 0],
            },
          })),
          barMaxWidth: 22,
        },
      ],
    }
  }, [ranking])

  return (
    <div className="space-y-4">
      <section className="xh-card p-4 sm:p-5">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <div className="text-[11px] font-semibold tracking-wider text-orange-600 uppercase">Alpha Board</div>
            <h1 className="text-[22px] sm:text-2xl font-extrabold text-stone-900 mt-0.5 tracking-tight">网格策略超额收益榜</h1>
            <p className="text-[13px] text-stone-500 mt-1.5 leading-relaxed max-w-xl">
              每只 ETF 按窗口内「网格全账户收益 − 满仓持有」最高的参数组合回测。榜单分两段：网格整体收益为正的在前，整体收益为负的在后并标「减少亏损」；各段内按超额 Alpha 从高到低。震荡里超额更明显；单边上涨时网格常常跑不过躺平。
            </p>
          </div>
          <div className="flex flex-col items-end gap-2">
            <div className="xh-seg">
              <button type="button" className={mode === 'daily' ? 'on' : ''} onClick={() => switchMode('daily')}>
                日线稳健版
              </button>
              <button type="button" className={mode === 'intraday' ? 'on' : ''} onClick={() => switchMode('intraday')}>
                分时高频版
              </button>
            </div>
            <div className="xh-seg">
              {windows.map((w) => (
                <button
                  key={w.days}
                  type="button"
                  className={windowDays === w.days ? 'on' : ''}
                  disabled={loading}
                  onClick={() => switchWindow(w.days)}
                >
                  {w.label}
                </button>
              ))}
            </div>
          </div>
        </div>

        {mode === 'intraday' && (
          <div className="mt-3 rounded-xl border border-amber-200 bg-amber-50 px-3 py-2.5 text-[13px] text-amber-900">
            分时高频版用新浪 5 分钟 K 线回测（非官方，约 1970 根上限）。适合持仓几天到大约一个月、愿意盯盘的场景。失败会明确提示，不会伪造分钟数据。
          </div>
        )}

        <div className="mt-3 flex flex-wrap items-center gap-2">
          <button className="xh-btn" disabled={loading} onClick={() => load(windowDays, useSynthetic, mode, true)}>
            {loading ? '扫描中…' : '刷新榜单'}
          </button>
          {data && (
            <>
              <span className={`badge ${data.is_synthetic ? 'warn' : 'ok'}`}>
                {data.is_synthetic ? '示例数据' : data.mode === 'intraday_hf' ? '新浪分钟线' : '真实行情数据'}
              </span>
              <span className="badge info">{data.period_label}</span>
              <span className="badge info">共 {data.universe_count} 只</span>
              <span className="badge info">{data.mode_label}</span>
            </>
          )}
          <UpdatedAt data={data} />
        </div>
        {error && <div className="mt-3 text-sm text-red-600">{error}</div>}
        {data && (data.stale || data.refreshing) && (
          <div
            className="mt-3 flex flex-wrap items-center gap-x-2 gap-y-1 rounded-xl border border-sky-200 bg-sky-50 px-3 py-2 text-[13px] text-sky-900"
            data-testid="home-stale-notice"
          >
            <span>
              当前显示的是{data.generated_at ? ` ${data.generated_at}（北京时间）` : '上一次'}生成的快照
              {data.refreshing
                ? '，后台正在更新最新数据，稍后可点刷新查看。'
                : '，最近一次后台更新没有成功，可点刷新重试。'}
            </span>
            <button
              type="button"
              className="underline underline-offset-2 text-sky-700 hover:text-sky-900 disabled:opacity-50"
              disabled={loading}
              onClick={() => load(windowDays, useSynthetic, mode)}
            >
              刷新
            </button>
          </div>
        )}
        {data?.universe_note && <p className="mt-2 text-[11px] text-stone-400">{data.universe_note}</p>}
      </section>

      <section className="xh-card p-3 sm:p-4">
        <div className="flex items-center justify-between px-1 mb-1">
          <h2 className="text-[15px] font-bold text-stone-800">超额收益（Alpha）</h2>
          <span className="text-[11px] text-stone-400">点柱或表格可进详情</span>
        </div>
        {ranking.length > 0 && (
          <div className="flex flex-wrap items-center gap-x-4 gap-y-1 px-1 mb-1 text-[11px] text-stone-500">
            <span className="inline-flex items-center gap-1">
              <i className="inline-block w-2.5 h-2.5 rounded-sm bg-gradient-to-b from-orange-400 to-red-500" />
              整体收益为正
            </span>
            <span className="inline-flex items-center gap-1">
              <i className="inline-block w-2.5 h-2.5 rounded-sm bg-slate-300" />
              整体收益为负 · 减少亏损（比满仓持有亏得少，整体仍亏）
            </span>
            <span className="text-stone-400">前段在左、后段在右，段内按超额 Alpha 从高到低；表格序号各段分别从 1 开始</span>
          </div>
        )}
        {loading && !data ? (
          <div className="h-64 grid place-items-center text-center px-4" data-testid="home-loading">
            <div>
              <div className="text-stone-600 text-sm font-semibold">正在拉取行情并回测…（已等待 {elapsed} 秒）</div>
              <div className="mt-2 text-[12px] text-stone-400 leading-relaxed max-w-md">
                {mode === 'daily'
                  ? '有缓存时几秒内打开；服务端会在启动后和每个交易日 15:06 之后自动预热，一般打开就是现成结果。若恰好赶上真正的冷启动，需要把扫描池全部重算一遍，多核并行下通常约 1～2 分钟（日线 365 天可能略多于 2 分钟，另含拉取行情的时间），请保持页面打开，不用反复刷新。'
                  : '分时模式需要逐只拉取分钟线并重算，全部标的冷启动可能需要 6～15 分钟甚至更久，请保持页面打开。'}
              </div>
            </div>
          </div>
        ) : ranking.length ? (
          <>
          <div className="overflow-x-auto xh-bar-scroll">
          {/* 每只至少约 20px 宽：桌面放得下 42 只；手机放不下时图表横向滑动，竖排名称不重叠 */}
          <div style={{ minWidth: Math.max(320, ranking.length * 20 + 48) }}>
          <ReactECharts
            option={chartOption}
            style={{ height: 360, cursor: 'pointer' }}
            opts={{ renderer: 'canvas' }}
            onEvents={{
              click: (p: any) => {
                const row = ranking[p?.dataIndex]
                if (row?.thscode) goDetail(row.thscode)
              },
            }}
          />
          </div>
          </div>
          {ranking.length * 20 + 48 > 340 && (
            <div className="xh-scroll-hint sm:hidden">← 左右滑动查看全部 {ranking.length} 只 →</div>
          )}
          </>
        ) : (
          <div className="h-40 grid place-items-center text-stone-400 text-sm">{loading ? '扫描中…' : '暂无可用排名'}</div>
        )}

        {ranking.length > 0 && (
          <p className="px-1 mt-2 text-[11px] text-stone-400 leading-relaxed">
            {data?.metric_definitions?.anchor_comparison ||
              '超额 Alpha 主口径用首日开盘锚点（无前视）；中性为双路径平均；步长按窗前 ATR×最多 2 倍定尺度。「中枢锚点超额」为参考对照。榜单排序只按主口径。'}
            <br />
            超额 Alpha = 仓位效应（网格平时不满仓，下跌时少亏、上涨时少赚）+ 网格净贡献（相对同一份初始底仓静态持有，网格买卖本身多赚 / 少赚的部分）。
            基准与网格同一起跑线：首日开盘价买入，扣同一套佣金与每笔 1 跳滑点。「跑赢满仓天数占比」是网格累计收益高于满仓持有的天数比例，不是单笔交易胜率。
            「网内占比」是回测窗内收盘价落在网格区间内的 K 线占比，「空仓占比」是日终持仓为 0 的 K 线占比；网内占比低于 50%（标黄）说明窗口里大部分时间价格在网格之外。
          </p>
        )}

        {/* 手机端（<640px）：卡片式榜单，「抄作业」始终可见可点，名称不碎行 */}
        {ranking.length > 0 && (
          <div className="sm:hidden mt-2 space-y-2 xh-rank-cards">
            {ranking.map((r: any, i: number) => {
              const loss = isLossReduced(r)
              const prev = i > 0 ? ranking[i - 1] : null
              const showSep = loss && (!prev || !isLossReduced(prev))
              const rank = r.rank_in_tier ?? i + 1
              const center = r.anchor_comparison?.center_anchor
              const gap = r.anchor_comparison?.alpha_gap_center_minus_first_open
              return (
                <Fragment key={`m-${r.thscode}`}>
                  {showSep && (
                    <div className="rounded-lg bg-stone-100 px-3 py-2 text-[12px] text-stone-500 font-semibold">
                      {data?.loss_reduced_section_title || '以下整体收益为负（超额只表示比满仓持有少亏，网格本身仍是亏损）'}
                    </div>
                  )}
                  <div
                    role="link"
                    tabIndex={0}
                    onClick={() => goDetail(r.thscode)}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter' || e.key === ' ') {
                        e.preventDefault()
                        goDetail(r.thscode)
                      }
                    }}
                    className={`rounded-xl border border-stone-200/80 px-3 py-2.5 cursor-pointer active:bg-orange-50 ${loss ? 'bg-stone-50/60' : 'bg-white'}`}
                  >
                    <div className="flex items-start justify-between gap-2">
                      <div className="flex items-start gap-2 min-w-0">
                        <span className="shrink-0 mt-0.5 min-w-[22px] h-[22px] px-1 rounded-md bg-stone-100 text-stone-500 text-[12px] font-semibold grid place-items-center">
                          {rank}
                        </span>
                        <div className="min-w-0">
                          <div className="font-semibold text-stone-800 text-[14px] leading-snug">
                            {r.name}
                            {loss && (
                              <span className="ml-1.5 align-middle text-[10px] px-1.5 py-0.5 rounded-full bg-stone-200 text-stone-600 font-semibold whitespace-nowrap">
                                减少亏损
                              </span>
                            )}
                          </div>
                          <div className="text-[11px] text-stone-400">{r.thscode}</div>
                        </div>
                      </div>
                      <Link
                        className="xh-copy-link shrink-0 whitespace-nowrap text-orange-600 text-[13px] font-semibold"
                        to={detailHref(r.thscode, mode, windowDays)}
                        onClick={(e) => e.stopPropagation()}
                      >
                        抄作业 →
                      </Link>
                    </div>
                    <div className="mt-2 grid grid-cols-2 gap-2">
                      <div className="rounded-lg bg-orange-50/60 px-2 py-1.5">
                        <div className="text-[11px] text-stone-500">超额 Alpha（首日开盘）</div>
                        <div className={`text-[17px] font-extrabold ${loss ? 'text-stone-500' : r.alpha >= 0 ? 'text-orange-600' : 'text-stone-400'}`}>{pct(r.alpha)}</div>
                      </div>
                      <div className="rounded-lg bg-stone-50 px-2 py-1.5">
                        <div className="text-[11px] text-stone-500">中枢锚点超额（参考）</div>
                        <div className="text-[17px] font-bold text-stone-700">{center && center.ok ? pct(center.alpha) : '—'}</div>
                        {center && center.ok && gap != null && (
                          <div className="text-[10px] text-stone-400 whitespace-nowrap">
                            差 {gap >= 0 ? '+' : ''}
                            {(gap * 100).toFixed(2)} 个百分点
                          </div>
                        )}
                      </div>
                    </div>
                    <div className="mt-1.5 grid grid-cols-4 gap-1 text-[12px]">
                      <div>
                        <div className="text-[10px] text-stone-400">网格</div>
                        <div className={loss ? 'text-emerald-700' : 'text-rose-600'}>{pct(r.full_account_return)}</div>
                      </div>
                      <div>
                        <div className="text-[10px] text-stone-400">基准</div>
                        <div className="text-stone-700">{pct(r.benchmark_return)}</div>
                      </div>
                      <div>
                        <div className="text-[10px] text-stone-400 whitespace-nowrap">网格净贡献</div>
                        <div className={Number(r.grid_net_contribution) >= 0 ? 'text-rose-600' : 'text-emerald-700'}>{pct(r.grid_net_contribution)}</div>
                      </div>
                      <div>
                        <div className="text-[10px] text-stone-400 whitespace-nowrap">跑赢满仓天数</div>
                        <div className="text-stone-700">{pct(r.win_rate, 0)}</div>
                      </div>
                    </div>
                    <div className="mt-1.5 flex items-center justify-between gap-2 text-[12px]" data-testid="rank-in-band-m">
                      <span className={isInBandLow(r.in_band_ratio) ? 'text-amber-700 font-semibold' : 'text-stone-600'}>
                        网内占比 {pct(r.in_band_ratio, 0)}
                        {isInBandLow(r.in_band_ratio) && (
                          <span className="ml-1.5 align-middle text-[10px] px-1.5 py-0.5 rounded-full bg-amber-50 border border-amber-100 text-amber-700 font-semibold whitespace-nowrap">
                            多在网外
                          </span>
                        )}
                      </span>
                      <span className="text-stone-500 whitespace-nowrap">空仓占比 {pct(r.idle_cash_ratio, 0)}</span>
                    </div>
                  </div>
                </Fragment>
              )
            })}
          </div>
        )}

        <div className="hidden sm:block overflow-x-auto mt-1">
          <table className="xh-table xh-rank-table">
            <thead>
              <tr>
                <th>#</th>
                <th>ETF</th>
                <th>
                  超额 Alpha
                  <div className="text-[10px] font-normal text-stone-400">首日开盘 · 主口径</div>
                </th>
                <th>
                  中枢锚点超额
                  <div className="text-[10px] font-normal text-stone-400">参考 · 有前视</div>
                </th>
                <th>网格</th>
                <th>基准</th>
                <th>
                  网格净贡献
                  <div className="text-[10px] font-normal text-stone-400">相对静态底仓</div>
                </th>
                <th>ROIC</th>
                <th>
                  跑赢满仓天数占比
                  <div className="text-[10px] font-normal text-stone-400">非交易胜率</div>
                </th>
                <th>
                  网内占比
                  <div className="text-[10px] font-normal text-stone-400 whitespace-nowrap">下方为空仓占比</div>
                </th>
                <th></th>
              </tr>
            </thead>
            <tbody>
              {ranking.map((r: any, i: number) => {
                const loss = isLossReduced(r)
                const prev = i > 0 ? ranking[i - 1] : null
                const showSep = loss && (!prev || !isLossReduced(prev))
                const rank = r.rank_in_tier ?? i + 1
                return (
                  <Fragment key={r.thscode}>
                    {showSep && (
                      <tr className="bg-stone-50">
                        <td colSpan={11} className="text-[12px] text-stone-500 font-semibold py-2">
                          {data?.loss_reduced_section_title || '以下整体收益为负（超额只表示比满仓持有少亏，网格本身仍是亏损）'}
                        </td>
                      </tr>
                    )}
                    <tr
                      className={`cursor-pointer hover:bg-orange-50/50 ${loss ? 'bg-stone-50/40' : ''}`}
                      onClick={() => goDetail(r.thscode)}
                      title="点击查看详情"
                    >
                      <td className="text-stone-400">{rank}</td>
                      <td>
                        <div className="font-semibold text-stone-800 flex items-center gap-1.5 flex-wrap">
                          {r.name}
                          {loss && (
                            <span
                              className="text-[10px] px-1.5 py-0.5 rounded-full bg-stone-200 text-stone-600 font-semibold"
                              title="比满仓持有亏得少，但网格整体收益仍为负"
                            >
                              减少亏损
                            </span>
                          )}
                        </div>
                        <div className="text-[11px] text-stone-400">{r.thscode}</div>
                      </td>
                      <td className={`font-bold ${loss ? 'text-stone-500' : r.alpha >= 0 ? 'text-orange-600' : 'text-stone-400'}`}>{pct(r.alpha)}</td>
                      {(() => {
                        const center = r.anchor_comparison?.center_anchor
                        if (!center || !center.ok) return <td className="text-stone-400">—</td>
                        const gap = r.anchor_comparison?.alpha_gap_center_minus_first_open
                        return (
                          <td
                            className="text-stone-700"
                            title={`中枢锚点 ${center.anchor_price ?? '—'}· 买 ${stepPct(center.buy_delta)} / 卖 ${stepPct(center.sell_delta)} · 切分 ${center.fund_slices ?? '—'} 笔${center.search_boundary_note ? ' · ' + center.search_boundary_note : ''}`}
                          >
                            <div className="font-semibold">{pct(center.alpha)}</div>
                            {gap != null && (
                              <div className="text-[10px] text-stone-400 whitespace-nowrap">
                                差 {gap >= 0 ? '+' : ''}
                                {(gap * 100).toFixed(2)} 个百分点
                              </div>
                            )}
                          </td>
                        )
                      })()}
                      <td className={loss ? 'text-emerald-700' : 'text-rose-600'}>{pct(r.full_account_return)}</td>
                      <td>{pct(r.benchmark_return)}</td>
                      <td
                        className={Number(r.grid_net_contribution) >= 0 ? 'text-rose-600' : 'text-emerald-700'}
                        title={`静态底仓收益 ${pct(r.static_base_return)}；仓位效应（少持仓抗跌）${pct(r.holding_effect)}`}
                      >
                        {pct(r.grid_net_contribution)}
                      </td>
                      <td>{pct(r.roic)}</td>
                      <td>{pct(r.win_rate)}</td>
                      <td
                        data-testid="rank-in-band"
                        title={
                          isInBandLow(r.in_band_ratio)
                            ? r.in_band_fallback
                              ? '窗口走势偏单边：没有任何一组参数能让价格有一半以上的时间在网格内，当前参数为兜底选择'
                              : '窗口内价格有一半以上的时间在网格区间之外'
                            : '回测窗内收盘价在网格区间内的 K 线占比'
                        }
                      >
                        <div className={isInBandLow(r.in_band_ratio) ? 'font-semibold text-amber-700 whitespace-nowrap' : 'text-stone-700 whitespace-nowrap'}>
                          {pct(r.in_band_ratio, 1)}
                          {isInBandLow(r.in_band_ratio) && (
                            <span className="ml-1 align-middle text-[10px] px-1.5 py-0.5 rounded-full bg-amber-50 border border-amber-100 text-amber-700">
                              多在网外
                            </span>
                          )}
                        </div>
                        <div className="text-[10px] text-stone-400 whitespace-nowrap">空仓 {pct(r.idle_cash_ratio, 1)}</div>
                      </td>
                      <td>
                        <Link
                          className="text-orange-600 text-[13px] font-semibold whitespace-nowrap"
                          to={detailHref(r.thscode, mode, windowDays)}
                          onClick={(e) => e.stopPropagation()}
                        >
                          抄作业 →
                        </Link>
                      </td>
                    </tr>
                  </Fragment>
                )
              })}
            </tbody>
          </table>
        </div>
      </section>

      <section className="xh-card p-4">
        <div className="flex items-end justify-between gap-2 mb-1">
          <div>
            <h2 className="text-[17px] font-bold text-stone-900">回测模拟状态（非实盘指令）</h2>
            <p className="text-[12px] text-stone-500 mt-0.5">
              {data?.signal_date ? dateOnly(data.signal_date) : '—'} · 回测账户最后一个交易日的模拟成交：低吸=模拟买入 · 高抛=模拟卖出 · 观望=当日无模拟成交。
              回测格线锚在回测窗首日开盘价，与今天按最新收盘价重建的配置单不同，请勿直接照此下单。
            </p>
          </div>
        </div>
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-3 mt-3">
          {(data?.signals || []).map((s: any) => (
            <Link
              key={s.thscode}
              to={detailHref(s.thscode, mode, windowDays)}
              className="rounded-2xl border border-stone-200/80 bg-gradient-to-br from-white to-orange-50/40 p-3.5 hover:border-orange-300 hover:shadow-md transition"
            >
              <div className="flex items-start justify-between gap-2">
                <div className="min-w-0">
                  <div className="font-semibold text-stone-900 text-[14px] truncate">{s.name}</div>
                  <div className="text-[11px] text-stone-400">{s.thscode}</div>
                </div>
                <span
                  className={`text-[11px] px-2 py-0.5 rounded-full font-semibold ${
                    s.tag_key === 'buy'
                      ? 'bg-emerald-100 text-emerald-700'
                      : s.tag_key === 'sell'
                        ? 'bg-rose-100 text-rose-700'
                        : 'bg-stone-100 text-stone-600'
                  }`}
                >
                  {s.tag}
                </span>
              </div>
              <div className="mt-3 flex items-end justify-between">
                <div>
                  <div className="text-[22px] font-extrabold tracking-tight text-stone-900">{s.price ?? '—'}</div>
                  <div className={`text-[12px] mt-0.5 ${Number(s.pct) >= 0 ? 'text-rose-600' : 'text-emerald-600'}`}>
                    {s.pct_label || '—'}
                  </div>
                </div>
                <div className="text-right text-[12px] text-stone-500">
                  <div>仓率</div>
                  <div className="font-semibold text-stone-700">{pct(s.position_rate, 0)}</div>
                </div>
              </div>
            </Link>
          ))}
        </div>
      </section>
    </div>
  )
}
