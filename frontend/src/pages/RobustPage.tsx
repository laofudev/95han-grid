import ReactECharts from 'echarts-for-react'
import { useResearch } from '@/lib/store'
import { resultDirName } from '@/lib/api'
import { money, pct } from '@/lib/utils'

export function RobustPage() {
  const { result } = useResearch()
  if (!result) {
    return <div className="card p-8 text-center text-[var(--muted)]">请先运行研究</div>
  }

  const dirname = resultDirName(result.result_dir)
  const wf = result.walkforward
  const heat = wf?.heatmap ?? []
  const ks = Array.from(new Set(heat.map((h) => h.k))).sort((a, b) => a - b)
  const ws = Array.from(new Set(heat.map((h) => h.width))).sort((a, b) => a - b)
  const scoreMap = new Map(heat.map((h) => [`${h.k}|${h.width}`, h]))

  const heatOption = {
    backgroundColor: 'transparent',
    animation: false,
    tooltip: {
      position: 'top',
      formatter: (p: any) => {
        const cell = scoreMap.get(`${ks[p.data[0]]}|${ws[p.data[1]]}`)
        if (!cell) return '无可行分'
        return `k=${cell.k}, 宽=${cell.width}<br/>评分 ${cell.score.toFixed(4)}<br/>q=${cell.quantity}${
          cell.selected ? '<br/>入选' : cell.plateau_member ? '<br/>平台成员' : ''
        }`
      },
    },
    grid: { left: 60, right: 130, top: 36, bottom: 56 },
    xAxis: {
      type: 'category',
      data: ks.map(String),
      name: 'k',
      axisLabel: { color: '#93a0b8' },
    },
    yAxis: {
      type: 'category',
      data: ws.map(String),
      name: '宽度',
      axisLabel: { color: '#93a0b8' },
    },
    visualMap: {
      min: heat.length ? Math.min(...heat.map((h) => h.score)) : -1,
      max: heat.length ? Math.max(...heat.map((h) => h.score)) : 1,
      calculable: true,
      orient: 'vertical',
      right: 8,
      top: 'middle',
      itemHeight: 180,
      textStyle: { color: '#93a0b8' },
      inRange: { color: ['#0f172a', '#0ea5e9', '#fbbf24'] },
    },
    series: [
      {
        type: 'heatmap',
        data: ks.flatMap((k, i) =>
          ws.map((w, j) => {
            const cell = scoreMap.get(`${k}|${w}`)
            return [i, j, cell ? cell.score : null]
          }),
        ),
        label: {
          show: true,
          formatter: (p: any) => (p.data[2] == null ? '不可行' : Number(p.data[2]).toFixed(3)),
          color: '#e8eefc',
          fontSize: 11,
        },
        itemStyle: { borderColor: '#0b1220', borderWidth: 2 },
      },
    ],
  }

  const fee = wf?.fee_sensitivity ?? []
  const feeOption = {
    backgroundColor: 'transparent',
    animation: false,
    tooltip: { trigger: 'axis' },
    legend: { data: ['终值', '总收益'], textStyle: { color: '#93a0b8' }, top: 0 },
    grid: { left: 64, right: 64, top: 52, bottom: 44 },
    xAxis: {
      type: 'category',
      data: fee.map((f) => f.scenario),
      axisLabel: { color: '#93a0b8' },
    },
    yAxis: [
      {
        type: 'value',
        name: '终值',
        axisLabel: { color: '#93a0b8' },
        splitLine: { lineStyle: { color: '#243049' } },
      },
      {
        type: 'value',
        name: '收益',
        axisLabel: { color: '#93a0b8', formatter: (v: number) => `${(v * 100).toFixed(0)}%` },
        splitLine: { show: false },
      },
    ],
    series: [
      {
        name: '终值',
        type: 'bar',
        data: fee.map((f) => f.final_equity),
        itemStyle: { color: '#38bdf8' },
      },
      {
        name: '总收益',
        type: 'line',
        yAxisIndex: 1,
        data: fee.map((f) => f.total_return),
        itemStyle: { color: '#fbbf24' },
      },
    ],
  }

  const sc = result.scenarios

  return (
    <div className="space-y-4">
      <section className="card p-5">
        <h1 className="text-xl font-semibold">稳健性与导出</h1>
        <p className="text-sm text-[var(--muted)] mt-1">
          结果依赖配置、代码版本与数据哈希。非审计估算请勿裁剪成收益截图单独传播。
        </p>
      </section>

      <section className="card p-5">
        <h2 className="font-medium mb-2">参数热图（k × 宽度，训练评分）</h2>
        {heat.length ? (
          <ReactECharts option={heatOption} style={{ height: 360 }} />
        ) : (
          <p className="text-sm text-[var(--muted)]">暂无热图数据（需先完成 Walk-forward 试验登记）</p>
        )}
      </section>

      <section className="card p-5">
        <h2 className="font-medium mb-2">费用敏感性（最后测试窗入选参数）</h2>
        {fee.length ? (
          <ReactECharts option={feeOption} style={{ height: 280 }} />
        ) : (
          <p className="text-sm text-[var(--muted)]">暂无费用敏感性结果</p>
        )}
      </section>

      <section className="card p-5">
        <h2 className="font-medium mb-2">三情景变化</h2>
        {result.ok && sc ? (
          <table>
            <thead>
              <tr>
                <th>情景</th>
                <th>终值</th>
                <th>总收益</th>
                <th>最大回撤</th>
                <th>路径</th>
              </tr>
            </thead>
            <tbody>
              {(['conservative', 'neutral', 'optimistic'] as const).map((k) => {
                const m = sc[k]
                if (!m) return null
                const label = k === 'conservative' ? '保守' : k === 'neutral' ? '中性' : '乐观'
                return (
                  <tr key={k}>
                    <td>{label}</td>
                    <td>{money(m.final_equity)}</td>
                    <td>{pct(m.total_return)}</td>
                    <td>{pct(m.max_drawdown)}</td>
                    <td>{m.path_label}</td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        ) : (
          <p className="text-sm text-[var(--muted)]">无可行回测结果</p>
        )}
        <p className="text-xs text-[var(--muted)] mt-2">
          歧义 K 线占比：{pct(result.ambiguous_bar_ratio)}
          {result.ambiguity && (
            <>
              （{result.ambiguity.ambiguous_bars} / {result.ambiguity.total_bars} 个交易日；
              有网格成交的交易日中占 {pct(result.ambiguity.ratio_event_days)}）
            </>
          )}
          。口径：逐根日线从相同盘前状态比较 O→H→L→C 与 O→L→H→C 两条路径的当日成交与日终现金、库存。
        </p>
      </section>

      <section className="card p-5">
        <h2 className="font-medium mb-2">候选筛选摘要</h2>
        <p className="text-sm mb-3">
          单次候选 {result.candidate_count ?? 0}，可行 {result.feasible_count ?? 0}；
          Walk-forward 累计试验 {wf?.trial_count ?? 0}。
        </p>
        {result.rejected_candidates && result.rejected_candidates.length > 0 && (
          <div className="max-h-48 overflow-auto">
            <table>
              <thead>
                <tr>
                  <th>k</th>
                  <th>宽度倍数</th>
                  <th>拒绝原因</th>
                </tr>
              </thead>
              <tbody>
                {result.rejected_candidates.slice(0, 80).map((r, i) => (
                  <tr key={i}>
                    <td>{r.k}</td>
                    <td>{r.width}</td>
                    <td>{r.reason}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <section className="card p-5">
        <h2 className="font-medium mb-2">导出下载</h2>
        {dirname ? (
          <div className="space-y-3 text-sm">
            <p>
              结果目录：<code className="text-cyan-300">{result.result_dir}</code>
            </p>
            <div className="flex flex-wrap gap-3">
              <a className="primary inline-block no-underline" href={`/api/results/${dirname}/download/json`}>
                下载 research_result.json
              </a>
              <a
                className="primary inline-block no-underline"
                style={{ background: 'linear-gradient(135deg,#0f766e,#0891b2)' }}
                href={`/api/results/${dirname}/download/zip`}
              >
                下载完整结果目录 ZIP
              </a>
            </div>
            <ul className="list-disc pl-5 text-[var(--muted)]">
              <li>config.json / raw_manifest.json / research_result.json / walkforward.json</li>
              <li>clean_data.parquet / candidate_trials.parquet / wf_trials.parquet</li>
              <li>trades.parquet / daily_equity.parquet / oos_continuous_equity.parquet</li>
            </ul>
            <p className="text-xs text-[var(--muted)]">API Key 不会写入结果目录。代码版本：{result.code_version}</p>
          </div>
        ) : (
          <p className="text-sm text-[var(--muted)]">本次未生成结果目录。</p>
        )}
      </section>
    </div>
  )
}
