import { useResearch } from '@/lib/store'
import { money, pct } from '@/lib/utils'

export function StressPage() {
  const { result, form } = useResearch()
  if (!result?.ok || !result.selected) {
    return <div className="card p-8 text-center text-[var(--muted)]">请先完成一次可行研究</div>
  }
  const s = result.selected as Record<string, any>
  const sc = result.scenarios ?? {}

  return (
    <div className="space-y-4">
      <section className="card p-5">
        <h1 className="text-xl font-semibold">压力与破网</h1>
        <p className="text-sm text-[var(--muted)] mt-1">
          下破后暂停网格外买入，不自动加倍补仓；重建网格不会清零历史亏损。
        </p>
        <div className="grid md:grid-cols-4 gap-3 mt-4">
          <Stat label="压力价 S" value={money(s.stress_price, 3)} />
          <Stat label="压力损失（近似）" value={`${money(s.stress_loss)}（${pct(s.stress_loss_rate)}）`} />
          <Stat label="最大库存（理论）" value={`${(s.n_down + s.n_up) * s.quantity_per_grid} 份`} />
          <Stat label="预留现金" value={money(form.reserve_cash)} />
        </div>
      </section>

      <section className="card p-5">
        <h2 className="font-medium mb-2">Episode 规则</h2>
        <ul className="text-sm space-y-2 list-disc pl-5 text-[var(--muted)]">
          <li>价格向上突破上轨：不追买、不自动抬高格线；记录区间外时间。</li>
          <li>价格向下突破下轨：暂停新的网格外买入；已有库存继续计量浮亏。</li>
          <li>每次新建网格分配唯一 episode_id；账户现金、费用与已实现盈亏连续继承。</li>
          <li>当前 episode：{s.episode_id}</li>
        </ul>
      </section>

      <section className="card p-5">
        <h2 className="font-medium mb-3">三情景区间外与库存（并列展示）</h2>
        <table>
          <thead>
            <tr>
              <th>情景</th>
              <th>路径</th>
              <th>区间外天数</th>
              <th>平均库存</th>
              <th>最大库存</th>
              <th>未平仓批次</th>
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
                  <td>{m.path_label}</td>
                  <td>{m.days_out_of_band}</td>
                  <td>{money(m.avg_inventory, 0)}</td>
                  <td>{money(m.max_inventory, 0)}</td>
                  <td>{m.open_lots}</td>
                </tr>
              )
            })}
          </tbody>
        </table>
      </section>
    </div>
  )
}

function Stat({ label, value }: { label: string; value: string }) {
  return (
    <div className="rounded-xl border border-[var(--border)] bg-[#0d1526] p-3">
      <div className="text-xs text-[var(--muted)]">{label}</div>
      <div className="text-base font-semibold mt-1">{value}</div>
    </div>
  )
}
