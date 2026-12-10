import ReactECharts from 'echarts-for-react'
import { useResearch } from '@/lib/store'
import { money, pct } from '@/lib/utils'

export function ParamsPage() {
  const { result } = useResearch()
  if (!result) return <div className="card p-8 text-center text-[var(--muted)]">请先在「数据与账户设置」运行研究</div>
  if (!result.ok || !result.selected) {
    return (
      <div className="card p-5">
        <h1 className="text-xl font-semibold mb-2">参数解释</h1>
        <p className="text-sm text-red-300">{result.error ?? '当前约束下无可行网格'}</p>
      </div>
    )
  }

  const s = result.selected
  const lines: number[] = s.lines ?? []
  const prices = result.price_series ?? []
  const narrow = s.narrowest_pair ?? {}
  const P0 = s.P0 as number
  const L = lines[0]
  const U = lines[lines.length - 1]

  const closes = prices.map((p) => p.close)
  const refs = [L, U, P0].filter((v) => typeof v === 'number' && Number.isFinite(v))
  const allVals = [...closes, ...refs]
  const lo = allVals.length ? Math.min(...allVals) : 0
  const hi = allVals.length ? Math.max(...allVals) : 1
  const pad = Math.max((hi - lo) * 0.06, 0.01)
  const yMin = Math.floor((lo - pad) * 10) / 10
  const yMax = Math.ceil((hi + pad) * 10) / 10

  const option = {
    backgroundColor: 'transparent',
    animation: false,
    tooltip: {
      trigger: 'axis',
      formatter: (params: any) => {
        const p = (params ?? []).find((x: any) => x.seriesName === '收盘价')
        if (!p) return ''
        return `${p.axisValue}<br/>收盘价 ${p.data}`
      },
    },
    legend: { data: ['收盘价', '下轨', '锚点', '上轨'], textStyle: { color: '#93a0b8' }, top: 0 },
    grid: { left: 52, right: 104, top: 44, bottom: 56 },
    xAxis: {
      type: 'category',
      data: prices.map((p) => p.date),
      axisLabel: { color: '#93a0b8', hideOverlap: true },
    },
    yAxis: {
      type: 'value',
      min: yMin,
      max: yMax,
      axisLabel: { color: '#93a0b8' },
      splitLine: { lineStyle: { color: '#243049' } },
    },
    series: [
      {
        name: '收盘价',
        type: 'line',
        showSymbol: false,
        data: closes,
        lineStyle: { color: '#38bdf8', width: 1.6 },
        z: 5,
      },
      {
        name: '上轨',
        type: 'line',
        data: [],
        lineStyle: { color: '#34d399' },
        markLine: {
          symbol: 'none',
          silent: true,
          animation: false,
          lineStyle: { color: '#34d399', width: 3, type: 'solid' },
          label: {
            show: true,
            position: 'end',
            distance: 6,
            formatter: `上轨 ${Number(U).toFixed(3)}`,
            color: '#34d399',
            fontWeight: 600,
          },
          data: [{ yAxis: U }],
        },
      },
      {
        name: '锚点',
        type: 'line',
        data: [],
        lineStyle: { color: '#fbbf24' },
        markLine: {
          symbol: 'none',
          silent: true,
          animation: false,
          lineStyle: { color: '#fbbf24', width: 2, type: 'dashed' },
          label: {
            show: true,
            position: 'end',
            distance: 6,
            formatter: `锚点 ${Number(P0).toFixed(3)}`,
            color: '#fbbf24',
            fontWeight: 600,
          },
          data: [{ yAxis: P0 }],
        },
      },
      {
        name: '下轨',
        type: 'line',
        data: [],
        lineStyle: { color: '#f87171' },
        markLine: {
          symbol: 'none',
          silent: true,
          animation: false,
          lineStyle: { color: '#f87171', width: 3, type: 'solid' },
          label: {
            show: true,
            position: 'end',
            distance: 6,
            formatter: `下轨 ${Number(L).toFixed(3)}`,
            color: '#f87171',
            fontWeight: 600,
          },
          data: [{ yAxis: L }],
        },
      },
    ],
  }

  const qBudgetFloor = Math.floor((s.q_budget as number) / 100) * 100
  const qRiskFloor = Math.floor((s.q_risk as number) / 100) * 100

  return (
    <div className="space-y-4">
      <section className="card p-5">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <h1 className="text-xl font-semibold">参数解释</h1>
            <p className="text-sm text-[var(--muted)] mt-1">
              当前约束下的稳健候选（非「最优」）。风险约束可能令大量现金保持未投资。
            </p>
          </div>
          <span className="badge ok">等比 · 等份额 · 无杠杆</span>
        </div>

        <div className="grid md:grid-cols-4 gap-3 mt-4">
          <Stat
            label="锚点 P0"
            value={money(s.P0, 3)}
            hint={
              result.anchor?.anchor_source === 'first_open_executable'
                ? `回测首日 ${result.anchor.anchor_date} 开盘价（可执行锚点）；初始底仓同价建仓`
                : undefined
            }
          />
          <Stat label="ATR20" value={money(s.atr20, 4)} />
          <Stat label="间距 δ" value={pct(s.delta)} />
          <Stat label="每格份额 q（已取整）" value={`${s.quantity_per_grid} 份`} />
          <Stat label="初始底仓" value={`${s.initial_inventory} 份`} />
          <Stat label="下方买入总额" value={money(s.lower_buy_notional)} />
          <Stat
            label="预算份额上限（取整前）"
            value={`${money(s.q_budget, 2)} → ${qBudgetFloor} 份`}
            hint="连续上限，向下取整到 100 份"
          />
          <Stat
            label="风险份额上限（取整前）"
            value={`${money(s.q_risk, 2)} → ${qRiskFloor} 份`}
            hint="与预算上限取较小值后再取整"
          />
        </div>
      </section>

      <section className="card p-5">
        <h2 className="font-medium mb-1">价格与格线</h2>
        <p className="text-xs text-[var(--muted)] mb-3">
          图中只标出上轨、下轨与锚点（带标签）；中间各格线不在图中绘制，完整价格见下方格线表。
        </p>
        <ReactECharts option={option} style={{ height: 360 }} />
      </section>

      <section className="card p-5 grid md:grid-cols-2 gap-6">
        <div>
          <h2 className="font-medium mb-2">格线表</h2>
          <div className="max-h-80 overflow-auto">
            <table>
              <thead>
                <tr>
                  <th>#</th>
                  <th>价格</th>
                  <th>角色</th>
                </tr>
              </thead>
              <tbody>
                {lines.map((g, i) => (
                  <tr key={`${g}-${i}`}>
                    <td>{i}</td>
                    <td>{g.toFixed(3)}</td>
                    <td className="text-[var(--muted)]">
                      {i < s.n_down ? '下方买入' : i === s.n_down ? '锚点' : '上方卖出'}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
        <div>
          <h2 className="font-medium mb-2">最窄格净循环</h2>
          <p className="text-sm text-[var(--muted)] mb-3">必须覆盖最低佣金；只看平均格不够。</p>
          <table>
            <tbody>
              <tr><td>买入价</td><td>{narrow.buy ?? '—'}</td></tr>
              <tr><td>卖出价</td><td>{narrow.sell ?? '—'}</td></tr>
              <tr><td>毛价差</td><td>{money(narrow.gross)}</td></tr>
              <tr><td>买入费用</td><td>{money(narrow.fee_buy)}</td></tr>
              <tr><td>卖出费用</td><td>{money(narrow.fee_sell)}</td></tr>
              <tr><td>净循环收益</td><td>{money(narrow.net)}</td></tr>
              <tr><td>费用／毛价差</td><td>{pct(narrow.fee_ratio)}</td></tr>
            </tbody>
          </table>
        </div>
      </section>
    </div>
  )
}

function Stat({ label, value, hint }: { label: string; value: string; hint?: string }) {
  return (
    <div className="rounded-xl border border-[var(--border)] bg-[#0d1526] p-3">
      <div className="text-xs text-[var(--muted)]">{label}</div>
      <div className="text-lg font-semibold mt-1">{value}</div>
      {hint && <div className="text-[11px] text-[var(--muted)] mt-1">{hint}</div>}
    </div>
  )
}
