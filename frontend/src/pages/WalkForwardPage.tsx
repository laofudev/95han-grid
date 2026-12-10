import ReactECharts from 'echarts-for-react'
import { useResearch } from '@/lib/store'
import { money, pct } from '@/lib/utils'

export function WalkForwardPage() {
  const { result } = useResearch()
  const wf = result?.walkforward

  if (!result) {
    return <div className="card p-8 text-center text-[var(--muted)]">请先运行研究</div>
  }
  if (!wf) {
    return (
      <div className="card p-6">
        <h1 className="text-xl font-semibold mb-2">Walk-forward</h1>
        <p className="text-sm text-[var(--muted)]">本次结果未包含 Walk-forward 数据。</p>
      </div>
    )
  }

  const windows = wf.windows ?? []
  const equity = wf.continuous_equity ?? []

  // 甘特式时间轴：横轴为日期，纵轴为窗口编号，灰=训练区间，蓝=测试区间
  const renderRange = (params: any, api: any) => {
    const idx = api.value(0)
    const startPt = api.coord([api.value(1), idx])
    const endPt = api.coord([api.value(2), idx])
    const band = api.size([0, 1])[1]
    const h = Math.min(Math.max(band * 0.5, 8), 26)
    return {
      type: 'rect',
      shape: { x: startPt[0], y: startPt[1] - h / 2, width: Math.max(endPt[0] - startPt[0], 2), height: h },
      style: api.style(),
    }
  }
  const timelineOption = {
    backgroundColor: 'transparent',
    animation: false,
    tooltip: {
      trigger: 'item',
      formatter: (p: any) => {
        const fmt = (ts: number) => new Date(ts).toISOString().slice(0, 10)
        const v = p.value
        return `${p.name}<br/>${fmt(v[1])} ~ ${fmt(v[2])}`
      },
    },
    legend: {
      top: 0,
      data: [
        { name: '训练区间', icon: 'rect', itemStyle: { color: '#64748b' } },
        { name: '测试区间', icon: 'rect', itemStyle: { color: '#38bdf8' } },
      ],
      textStyle: { color: '#93a0b8' },
    },
    grid: { left: 56, right: 36, top: 44, bottom: 44 },
    xAxis: {
      type: 'time',
      axisLabel: { color: '#93a0b8', hideOverlap: true, formatter: '{yyyy}-{MM}' },
      splitLine: { lineStyle: { color: '#243049' } },
    },
    yAxis: {
      type: 'category',
      data: windows.map((w) => w.window_id),
      inverse: true,
      axisLabel: { color: '#93a0b8' },
    },
    series: [
      {
        name: '训练区间',
        type: 'custom',
        renderItem: renderRange,
        encode: { x: [1, 2], y: 0 },
        itemStyle: { color: '#64748b' },
        data: windows.map((w, i) => ({
          name: `${w.window_id} 训练`,
          value: [i, +new Date(w.train_start), +new Date(w.train_end)],
        })),
      },
      {
        name: '测试区间',
        type: 'custom',
        renderItem: renderRange,
        encode: { x: [1, 2], y: 0 },
        itemStyle: { color: '#38bdf8' },
        data: windows.map((w, i) => ({
          name: `${w.window_id} 测试`,
          value: [i, +new Date(w.test_start), +new Date(w.test_end)],
        })),
      },
    ],
  }

  const oosOption = {
    backgroundColor: 'transparent',
    animation: false,
    tooltip: { trigger: 'axis' },
    legend: { data: ['连续样本外权益', '累计已实现盈亏'], textStyle: { color: '#93a0b8' }, top: 0 },
    grid: { left: 64, right: 64, top: 52, bottom: 56 },
    xAxis: {
      type: 'category',
      data: equity.map((d) => d.date),
      axisLabel: { color: '#93a0b8', hideOverlap: true },
    },
    yAxis: [
      {
        type: 'value',
        name: '总权益',
        scale: true,
        nameTextStyle: { color: '#93a0b8' },
        axisLabel: { color: '#93a0b8' },
        splitLine: { lineStyle: { color: '#243049' } },
      },
      {
        type: 'value',
        name: '已实现盈亏',
        scale: true,
        nameTextStyle: { color: '#93a0b8' },
        axisLabel: { color: '#93a0b8' },
        splitLine: { show: false },
      },
    ],
    series: [
      {
        name: '连续样本外权益',
        type: 'line',
        showSymbol: false,
        data: equity.map((d) => d.equity),
        lineStyle: { color: '#22d3ee', width: 2 },
      },
      {
        name: '累计已实现盈亏',
        type: 'line',
        yAxisIndex: 1,
        showSymbol: false,
        data: equity.map((d) => d.realized_pnl),
        lineStyle: { color: '#a78bfa', width: 1.2 },
      },
    ],
  }

  return (
    <div className="space-y-4">
      <section className="card p-5">
        <div className="flex flex-wrap items-center gap-2">
          <h1 className="text-xl font-semibold">Walk-forward</h1>
          <span className="badge ok">P3 已启用</span>
        </div>
        <p className="text-sm text-[var(--muted)] mt-2">
          时间顺序验证：仅用测试窗之前的数据选参；主曲线为连续账户视图（参数切换不清零亏损）。
          当前切分：训练 {wf.train_months} 个月 + 测试 {wf.test_months} 个月，步进 {wf.step_months} 个月。
        </p>
        <div className="flex flex-wrap gap-2 mt-3">
          <span className="badge info">窗口 {wf.window_count ?? 0}</span>
          <span className="badge info">试验登记 {wf.trial_count ?? 0}</span>
          <span className="badge info">平台容忍 ±{wf.plateau_tolerance ?? 0.02}</span>
        </div>
        {(wf.warnings?.length || 0) > 0 && (
          <ul className="mt-3 text-sm text-amber-200 list-disc pl-5 space-y-1">
            {wf.warnings!.map((w) => (
              <li key={w}>{w}</li>
            ))}
          </ul>
        )}
      </section>

      <section className="card p-5">
        <h2 className="font-medium mb-1">训练／测试时间轴</h2>
        <p className="text-xs text-[var(--muted)] mb-2">横轴为交易日期；每行对应一个滚动窗口：灰色为该窗训练区间，蓝色为其后的样本外测试区间（每个窗口只用测试开始前的数据选参）。</p>
        <ReactECharts option={timelineOption} style={{ height: 300 }} notMerge />
      </section>

      <section className="card p-5">
        <h2 className="font-medium mb-3">逐窗入选参数与独立测试表现</h2>
        <div className="overflow-auto">
          <table>
            <thead>
              <tr>
                <th>窗口</th>
                <th>训练区间</th>
                <th>测试区间</th>
                <th>试验/可行</th>
                <th>平台大小</th>
                <th>入选 k／宽／q</th>
                <th>部署锚点（测试首日开盘）</th>
                <th>训练分</th>
                <th>测试收益</th>
                <th>测试回撤</th>
                <th>连续权益快照</th>
              </tr>
            </thead>
            <tbody>
              {windows.map((w) => (
                <tr key={w.window_id}>
                  <td>{w.window_id}</td>
                  <td className="text-xs">
                    {w.train_start} ~ {w.train_end}
                  </td>
                  <td className="text-xs">
                    {w.test_start} ~ {w.test_end}
                  </td>
                  <td>
                    {w.trial_count}/{w.feasible_count}
                  </td>
                  <td>{w.plateau_size}</td>
                  <td className="text-xs">
                    {w.selected
                      ? `${Number(w.selected.k).toFixed(2)} / ${w.selected.width_down} / ${w.selected.quantity_per_grid}`
                      : '—'}
                  </td>
                  <td className="text-xs">
                    {w.selected?.P0 != null ? Number(w.selected.P0).toFixed(3) : '—'}
                  </td>
                  <td>{w.score != null ? w.score.toFixed(4) : '—'}</td>
                  <td>{w.independent_test ? pct(w.independent_test.total_return as number) : '—'}</td>
                  <td>{w.independent_test ? pct(w.independent_test.max_drawdown as number) : '—'}</td>
                  <td>{w.continuous_snapshot?.equity != null ? money(w.continuous_snapshot.equity as number) : '—'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <p className="text-xs text-[var(--muted)] mt-2">
          独立窗口用统一预算初始化，便于比较阶段有效性；连续账户视图继承现金、旧仓、费用与历史盈亏。
          每个窗口的训练评分按各训练子块开始时可见的锚点（子块首日开盘）重建格线；部署到测试窗时按测试首日开盘重新锚定，
          初始底仓按该开盘价建仓，不使用测试窗之后的数据。
        </p>
      </section>

      <section className="card p-5">
        <h2 className="font-medium mb-2">连续样本外权益（主曲线）</h2>
        {equity.length ? (
          <ReactECharts option={oosOption} style={{ height: 320 }} />
        ) : (
          <p className="text-sm text-[var(--muted)]">无连续样本外曲线</p>
        )}
      </section>

      <section className="card p-5 text-sm text-[var(--muted)]">
        <p>{wf.note}</p>
        <p className="mt-2">
          评分权重 λ（预登记）：
          {wf.score_lambdas
            ? Object.entries(wf.score_lambdas)
                .map(([k, v]) => `${k}=${v}`)
                .join('，')
            : '—'}
          。PBO／DSR：样本与试验结构不足时显示「未估计」，本版不输出看似专业的空数值。
        </p>
      </section>
    </div>
  )
}
