import { useMemo, useState } from 'react'
import { useResearch } from '@/lib/store'
import { runScan, type ScanResult, type ScanItem } from '@/lib/api'
import { money, pct } from '@/lib/utils'

const STATUS_LABEL: Record<string, string> = {
  ranked: '已排序',
  high_ambiguity: '高成交歧义',
  evidence_conflict: '证据冲突',
  data_insufficient: '数据不足',
  unsuitable: '不适合（硬门槛）',
}

function statusBadge(status: string) {
  const label = STATUS_LABEL[status] || status
  if (status === 'ranked') return <span className="badge ok">{label}</span>
  if (status === 'unsuitable') return <span className="badge danger">{label}</span>
  if (status === 'high_ambiguity' || status === 'evidence_conflict') return <span className="badge warn">{label}</span>
  return <span className="badge info">{label}</span>
}

export function ScanPage() {
  const { form } = useResearch()
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [result, setResult] = useState<ScanResult | null>(null)
  const [selected, setSelected] = useState<string | null>(null)

  const selectedItem: ScanItem | null = useMemo(() => {
    if (!result || !selected) return null
    return result.items.find((x) => x.thscode === selected) || null
  }, [result, selected])

  const onRun = async () => {
    setLoading(true)
    setError(null)
    try {
      const r = await runScan({
        start: form.start,
        end: form.end,
        use_synthetic: form.use_synthetic,
        budget: form.budget,
        reserve_cash: form.reserve_cash,
        fee_buffer: form.fee_buffer,
        commission_rate: form.commission_rate,
        min_commission: form.min_commission,
        stress_ratio: form.stress_ratio,
        max_stress_loss_rate: form.max_stress_loss_rate,
        settlement: form.settlement,
        net_margin_lambda: form.net_margin_lambda,
        top_n_plans: 5,
      })
      setResult(r)
      const firstWithPlans = r.items.find((x) => x.plans?.ok)
      setSelected(firstWithPlans?.thscode || r.items[0]?.thscode || null)
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setLoading(false)
    }
  }

  return (
    <div className="space-y-4">
      <section className="card p-5">
        <h1 className="text-xl font-semibold mb-1">扫描推荐</h1>
        <p className="text-sm text-[var(--muted)] mb-3">
          按研究报告第 5 节：先过硬门槛，再看最近状态与最近样本外证据，给同批 ETF 排序。
          排序只用于比较，输出叫「当前约束下的稳健候选」，不是最优、稳赚或推荐买入。
        </p>
        <div className="flex flex-wrap gap-3 items-center">
          <button className="primary" disabled={loading} onClick={() => void onRun()}>
            {loading ? '扫描中（批量拉数 + 样本外评估）…' : '开始扫描常见 ETF'}
          </button>
          <span className="text-xs text-[var(--muted)]">
            资金/费率沿用「数据与账户设置」；清单可在 backend/app/config/scan_universe.json 编辑。
          </span>
        </div>
        {error && <p className="mt-3 text-sm text-red-300">{error}</p>}
        {result && (
          <div className="mt-3 text-xs text-[var(--muted)] space-y-1">
            <div>
              扫描日 {result.scanned_at} · 数据 {result.data_start} ~ {result.data_end} · 共 {result.count} 只 ·
              硬门槛通过 {result.passed_hard} 只
            </div>
            <div>{result.universe.list_api_note}</div>
            <div>{result.framing}</div>
          </div>
        )}
      </section>

      {result && (
        <section className="card p-5 overflow-x-auto">
          <h2 className="text-lg font-semibold mb-2">排序表</h2>
          <div className="mb-3 text-xs text-[var(--muted)]">
            权重：
            {Object.entries(result.weights)
              .map(([k, w]) => `${k}=${(w * 100).toFixed(0)}%`)
              .join(' · ')}
          </div>
          <table className="w-full text-sm">
            <thead>
              <tr className="text-left text-[var(--muted)] border-b border-[var(--border)]">
                <th className="py-2 pr-2">#</th>
                <th className="py-2 pr-2">代码</th>
                <th className="py-2 pr-2">名称</th>
                <th className="py-2 pr-2">类别</th>
                <th className="py-2 pr-2">状态</th>
                <th className="py-2 pr-2">综合分</th>
                <th className="py-2 pr-2">近 ER</th>
                <th className="py-2 pr-2">样本外收益</th>
                <th className="py-2 pr-2">样本外回撤</th>
                <th className="py-2 pr-2">原因</th>
              </tr>
            </thead>
            <tbody>
              {result.items.map((it) => {
                const er =
                  it.recent?.er_short != null && it.recent?.er_long != null
                    ? ((it.recent.er_short + it.recent.er_long) / 2)
                    : it.recent?.er_short ?? it.recent?.er_long
                return (
                  <tr
                    key={it.thscode}
                    className={`border-b border-[var(--border)]/60 cursor-pointer hover:bg-white/5 ${
                      selected === it.thscode ? 'bg-blue-600/10' : ''
                    }`}
                    onClick={() => setSelected(it.thscode)}
                  >
                    <td className="py-2 pr-2">{it.rank}</td>
                    <td className="py-2 pr-2 font-mono">{it.thscode}</td>
                    <td className="py-2 pr-2">{it.name}</td>
                    <td className="py-2 pr-2">{it.category}</td>
                    <td className="py-2 pr-2">{statusBadge(it.status)}</td>
                    <td className="py-2 pr-2">{it.score == null ? '—' : it.score.toFixed(3)}</td>
                    <td className="py-2 pr-2">{er == null ? '—' : er.toFixed(3)}</td>
                    <td className="py-2 pr-2">
                      {it.evidence?.neutral_return == null ? '—' : pct(it.evidence.neutral_return)}
                    </td>
                    <td className="py-2 pr-2">
                      {it.evidence?.neutral_mdd == null ? '—' : pct(it.evidence.neutral_mdd)}
                    </td>
                    <td className="py-2 pr-2 max-w-xs truncate" title={it.summary}>
                      {it.summary}
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </section>
      )}

      {selectedItem && (
        <section className="card p-5 space-y-4">
          <div>
            <h2 className="text-lg font-semibold">
              {selectedItem.thscode} · {selectedItem.name}
            </h2>
            <div className="mt-1 flex flex-wrap gap-2 items-center">
              {statusBadge(selectedItem.status)}
              <span className="text-xs text-[var(--muted)]">{selectedItem.category}</span>
            </div>
            <ul className="mt-3 text-sm list-disc pl-5 space-y-1">
              {(selectedItem.reasons?.length ? selectedItem.reasons : [selectedItem.summary]).map((r, i) => (
                <li key={i}>{r}</li>
              ))}
            </ul>
          </div>

          {selectedItem.plans?.ok ? (
            <div className="space-y-4">
              <div>
                <h3 className="font-medium">当前网格方案</h3>
                <p className="text-xs text-[var(--muted)] mt-1">
                  锚点 {selectedItem.plans.anchor_date} 收盘价 {selectedItem.plans.anchor_price?.toFixed(3)} ·{' '}
                  {selectedItem.plans.disclaimer}
                </p>
              </div>
              {selectedItem.plans.plans.map((p) => (
                <div key={p.label_key} className="rounded-xl border border-[var(--border)] p-4 bg-black/20">
                  <div className="flex flex-wrap justify-between gap-2 mb-2">
                    <div className="font-medium">
                      {p.label} · {p.framing}
                    </div>
                    <div className="text-xs text-[var(--muted)]">
                      δ={(p.delta * 100).toFixed(2)}% · k={p.k.toFixed(2)} · 宽 {p.width_down}×ATR%
                    </div>
                  </div>
                  <div className="grid md:grid-cols-4 gap-3 text-sm mb-3">
                    <div>上下轨：{p.lower?.toFixed(3)} ~ {p.upper?.toFixed(3)}</div>
                    <div>每格份额：{p.quantity_per_grid}</div>
                    <div>初始底仓：{p.initial_inventory}</div>
                    <div>
                      压力损失：{money(p.stress_loss)}（{(p.stress_loss_rate * 100).toFixed(1)}%）
                    </div>
                    <div>预留现金：{money(p.reserve_cash_config ?? 0)}</div>
                    <div>压力价：{p.stress_price?.toFixed(3)}</div>
                    <div>格数：下 {p.n_down} / 上 {p.n_up}</div>
                    <div>最窄格净收益：{p.narrowest_pair?.net ?? '—'}</div>
                  </div>
                  {p.past_oos && (
                    <div className="text-xs text-[var(--muted)] mb-2">
                      过去样本外（{p.past_oos.test_start} ~ {p.past_oos.test_end}）：中性收益{' '}
                      {p.past_oos.neutral_return == null ? '—' : pct(p.past_oos.neutral_return)}，回撤{' '}
                      {p.past_oos.neutral_mdd == null ? '—' : pct(p.past_oos.neutral_mdd)}，区间外{' '}
                      {p.past_oos.oob_ratio == null ? '—' : pct(p.past_oos.oob_ratio)}。
                      {p.past_oos.note}
                    </div>
                  )}
                  {p.failure_modes && (
                    <div className="text-xs text-[var(--muted)] mb-2">
                      失效情形：{p.failure_modes.join('；')}
                    </div>
                  )}
                  <div className="overflow-x-auto">
                    <table className="w-full text-xs">
                      <thead>
                        <tr className="text-[var(--muted)] border-b border-[var(--border)]">
                          <th className="py-1 text-left">格线序号</th>
                          <th className="py-1 text-left">价格</th>
                          <th className="py-1 text-left">相对锚点</th>
                          <th className="py-1 text-left">说明</th>
                        </tr>
                      </thead>
                      <tbody>
                        {p.lines.map((px, idx) => {
                          const mid = p.n_down
                          let tip = '买入等待线'
                          if (idx === mid) tip = '锚点附近'
                          if (idx > mid) tip = '上方卖出/底仓线'
                          if (idx < mid) tip = '下方买入线'
                          return (
                            <tr key={idx} className="border-b border-[var(--border)]/40">
                              <td className="py-1">{idx - mid}</td>
                              <td className="py-1 font-mono">{px.toFixed(3)}</td>
                              <td className="py-1">{(((px / p.anchor_price) - 1) * 100).toFixed(2)}%</td>
                              <td className="py-1">{tip}</td>
                            </tr>
                          )
                        })}
                      </tbody>
                    </table>
                  </div>
                </div>
              ))}
            </div>
          ) : (
            <div className="text-sm text-[var(--muted)]">
              {selectedItem.hard_passed
                ? '未生成当前方案（可能未进入前若干名）。可点排序更靠前的标的查看。'
                : `硬门槛未通过：${(selectedItem.hard_reasons || []).join('；') || selectedItem.summary}`}
            </div>
          )}
        </section>
      )}
    </div>
  )
}
