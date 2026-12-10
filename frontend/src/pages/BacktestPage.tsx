import ReactECharts from 'echarts-for-react'
import { useResearch } from '@/lib/store'
import { reasonLabel } from '@/lib/api'
import { money, pct } from '@/lib/utils'

export function BacktestPage() {
  const { result } = useResearch()
  if (!result?.ok) {
    return <div className="card p-8 text-center text-[var(--muted)]">请先完成一次可行研究</div>
  }
  const series = result.equity_series ?? []
  const sc = result.scenarios ?? {}
  const trades = result.trades ?? []
  const prices = result.price_series ?? []
  const bhStart = prices.length ? prices[0] : null
  const bhEnd = prices.length ? prices[prices.length - 1] : null
  const bhPriceChange = bhStart && bhEnd && bhStart.close ? bhEnd.close / bhStart.close - 1 : null
  const maxDd = Math.max(...series.map((d) => d.drawdown ?? 0), 0.01)

  const equityOption = {
    backgroundColor: 'transparent',
    animation: false,
    tooltip: { trigger: 'axis' },
    legend: { data: ['总权益'], textStyle: { color: '#93a0b8' }, top: 0 },
    grid: { left: 56, right: 24, top: 36, bottom: 36 },
    xAxis: {
      type: 'category',
      data: series.map((d) => d.date),
      axisLabel: { color: '#93a0b8', hideOverlap: true },
    },
    yAxis: {
      type: 'value',
      scale: true,
      axisLabel: { color: '#93a0b8' },
      splitLine: { lineStyle: { color: '#243049' } },
    },
    series: [
      {
        name: '总权益',
        type: 'line',
        showSymbol: false,
        data: series.map((d) => d.equity),
        lineStyle: { color: '#22d3ee', width: 2 },
        areaStyle: { color: 'rgba(34,211,238,0.08)' },
      },
    ],
  }

  const ddOption = {
    backgroundColor: 'transparent',
    animation: false,
    tooltip: {
      trigger: 'axis',
      valueFormatter: (v: number) => `${(v * 100).toFixed(2)}%`,
    },
    legend: { data: ['回撤'], textStyle: { color: '#93a0b8' }, top: 0 },
    grid: { left: 56, right: 24, top: 36, bottom: 36 },
    xAxis: {
      type: 'category',
      data: series.map((d) => d.date),
      axisLabel: { color: '#93a0b8', hideOverlap: true },
    },
    yAxis: {
      type: 'value',
      min: 0,
      max: Math.min(1, Math.ceil(maxDd * 100) / 100 + 0.01),
      axisLabel: {
        color: '#93a0b8',
        formatter: (v: number) => `${(v * 100).toFixed(1)}%`,
      },
      splitLine: { lineStyle: { color: '#243049' } },
    },
    series: [
      {
        name: '回撤',
        type: 'line',
        showSymbol: false,
        data: series.map((d) => d.drawdown ?? 0),
        lineStyle: { color: '#f87171', width: 1.4 },
        areaStyle: { color: 'rgba(248,113,113,0.18)' },
      },
    ],
  }

  const invOption = {
    backgroundColor: 'transparent',
    animation: false,
    tooltip: { trigger: 'axis' },
    legend: { data: ['现金', '持仓市值'], textStyle: { color: '#93a0b8' }, top: 0 },
    grid: { left: 56, right: 24, top: 40, bottom: 48 },
    xAxis: {
      type: 'category',
      data: series.map((d) => d.date),
      axisLabel: { color: '#93a0b8', hideOverlap: true, rotate: 0, margin: 12 },
    },
    yAxis: {
      type: 'value',
      axisLabel: { color: '#93a0b8' },
      splitLine: { lineStyle: { color: '#243049' } },
    },
    series: [
      {
        name: '现金',
        type: 'line',
        stack: 'a',
        areaStyle: {},
        showSymbol: false,
        data: series.map((d) => d.cash),
        color: '#64748b',
      },
      {
        name: '持仓市值',
        type: 'line',
        stack: 'a',
        areaStyle: {},
        showSymbol: false,
        data: series.map((d) => d.quantity * d.price),
        color: '#3b82f6',
      },
    ],
  }

  return (
    <div className="space-y-4">
      <section className="card p-5">
        <h1 className="text-xl font-semibold">历史回测</h1>
        <p className="text-sm text-[var(--muted)] mt-1">
          主图为总账户权益（含未实现库存盈亏）。日线触价不等于真实成交；请并列阅读三情景。
        </p>
        {result.is_synthetic && (
          <div className="mt-2">
            <span className="badge warn">示例数据回测</span>
          </div>
        )}
      </section>

      <section className="card p-5">
        <h2 className="font-medium mb-3">三情景指标（并列）</h2>
        <table>
          <thead>
            <tr>
              <th>情景</th>
              <th>终值</th>
              <th>总收益</th>
              <th>年化</th>
              <th>最大回撤</th>
              <th>费用</th>
              <th>完成循环</th>
              <th>买入持有终值</th>
              <th>静态基准终值</th>
            </tr>
          </thead>
          <tbody>
            {(['conservative', 'neutral', 'optimistic'] as const).map((k) => {
              const m = sc[k]
              if (!m) return null
              const label = k === 'conservative' ? '保守' : k === 'neutral' ? '中性（主展示）' : '乐观'
              return (
                <tr key={k}>
                  <td>{label}</td>
                  <td>{money(m.final_equity)}</td>
                  <td>{pct(m.total_return)}</td>
                  <td>{pct(m.annualized_return)}</td>
                  <td>{pct(m.max_drawdown)}</td>
                  <td>{money(m.total_fees)}</td>
                  <td>{m.completed_cycles}</td>
                  <td>{money(m.buy_hold_final)}</td>
                  <td>{money(m.static_final)}</td>
                </tr>
              )
            })}
          </tbody>
        </table>
        <p className="text-xs text-[var(--muted)] mt-2">
          {bhStart && bhEnd && (
            <span className="block mt-1">
              买入持有基准：回测区间首日 {bhStart.date} 收盘 {bhStart.close.toFixed(3)} → 末日 {bhEnd.date} 收盘{' '}
              {bhEnd.close.toFixed(3)}，价格变动 {pct(bhPriceChange)}；按预算尽可能买入 100 份整数倍，余款留现金。
              买入持有按区间首日收盘价买入；网格的锚点与初始底仓按回测首日开盘价（可执行锚点）确定。
            </span>
          )}
          歧义 K 线占比：{pct(result.ambiguous_bar_ratio)}
          {result.ambiguity && (
            <>
              （{result.ambiguity.ambiguous_bars} / {result.ambiguity.total_bars} 个交易日；
              在有网格成交的 {result.ambiguity.event_days} 个交易日中占 {pct(result.ambiguity.ratio_event_days)}）
            </>
          )}
          。口径：对每根日线，从相同的盘前状态分别按 O→H→L→C 与 O→L→H→C 两条路径撮合，
          若当日成交序列、日终现金或库存不同，则该 K 线记为歧义。高低路径只是可解释包络，不是全部日内路径的严格上下界。
        </p>
      </section>

      <section className="card p-5">
        <h2 className="font-medium mb-2">中性情景 · 总权益</h2>
        <ReactECharts option={equityOption} style={{ height: 300 }} />
      </section>

      <section className="card p-5">
        <h2 className="font-medium mb-2">中性情景 · 回撤（独立子图，纵轴按数据自适应）</h2>
        <ReactECharts option={ddOption} style={{ height: 220 }} />
      </section>

      <section className="card p-5">
        <h2 className="font-medium mb-2">现金与持仓市值</h2>
        <ReactECharts option={invOption} style={{ height: 280 }} />
      </section>

      <section className="card p-5">
        <h2 className="font-medium mb-2">成交明细（中性，不含初始底仓）</h2>
        <div className="max-h-72 overflow-auto">
          <table>
            <thead>
              <tr>
                <th>日期</th>
                <th>方向</th>
                <th>数量</th>
                <th>价格</th>
                <th>费用</th>
                <th>原因</th>
              </tr>
            </thead>
            <tbody>
              {trades.slice(0, 200).map((t, i) => (
                <tr key={`${t.date}-${i}`}>
                  <td>{t.date}</td>
                  <td>{t.side === 'buy' ? '买' : '卖'}</td>
                  <td>{t.qty}</td>
                  <td>{t.price}</td>
                  <td>{money(t.fee)}</td>
                  <td>{reasonLabel(t.reason)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  )
}
