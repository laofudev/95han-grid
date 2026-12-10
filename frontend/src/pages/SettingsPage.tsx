import { useResearch } from '@/lib/store'
import type { ResearchRequest } from '@/lib/api'

export function SettingsPage() {
  const { form, setForm, run, loading, error, result, defaults } = useResearch()

  const set = <K extends keyof ResearchRequest>(key: K, value: ResearchRequest[K]) =>
    setForm({ ...form, [key]: value })

  return (
    <div className="space-y-4">
      <section className="card p-5">
        <h1 className="text-xl font-semibold mb-1">数据与账户设置</h1>
        <p className="text-sm text-[var(--muted)] mb-4">
          先确认数据口径、费用与风险预算。费用未确认时，结果仅为研究估算，不是精确账户收益。
        </p>

        <div className="grid md:grid-cols-3 gap-4">
          <div>
            <label>ETF 代码</label>
            <input value={form.thscode} onChange={(e) => set('thscode', e.target.value)} />
          </div>
          <div>
            <label>起始日期（YYYY-MM-DD）</label>
            <input
              type="text"
              inputMode="numeric"
              placeholder="2022-01-04"
              pattern="\d{4}-\d{2}-\d{2}"
              value={form.start}
              onChange={(e) => set('start', e.target.value)}
            />
          </div>
          <div>
            <label>结束日期（YYYY-MM-DD）</label>
            <input
              type="text"
              inputMode="numeric"
              placeholder="2025-12-31"
              pattern="\d{4}-\d{2}-\d{2}"
              value={form.end}
              onChange={(e) => set('end', e.target.value)}
            />
          </div>
          <div>
            <label>总预算（元）</label>
            <input type="number" value={form.budget} onChange={(e) => set('budget', Number(e.target.value))} />
          </div>
          <div>
            <label>预留现金</label>
            <input type="number" value={form.reserve_cash} onChange={(e) => set('reserve_cash', Number(e.target.value))} />
          </div>
          <div>
            <label>费用缓冲</label>
            <input type="number" value={form.fee_buffer} onChange={(e) => set('fee_buffer', Number(e.target.value))} />
          </div>
          <div>
            <label>比例佣金</label>
            <input type="number" step="0.00001" value={form.commission_rate} onChange={(e) => set('commission_rate', Number(e.target.value))} />
          </div>
          <div>
            <label>最低佣金（元）</label>
            <input type="number" value={form.min_commission} onChange={(e) => set('min_commission', Number(e.target.value))} />
          </div>
          <div>
            <label>交收规则</label>
            <select value={form.settlement} onChange={(e) => set('settlement', e.target.value)}>
              <option value="T+1">T+1（普通股票 ETF）</option>
              <option value="T+0">T+0（需自行确认品种规则）</option>
            </select>
          </div>
          <div>
            <label>压力价相对下轨跌幅</label>
            <input type="number" step="0.01" value={form.stress_ratio} onChange={(e) => set('stress_ratio', Number(e.target.value))} />
          </div>
          <div>
            <label>最大压力损失率</label>
            <input type="number" step="0.01" value={form.max_stress_loss_rate} onChange={(e) => set('max_stress_loss_rate', Number(e.target.value))} />
          </div>
          <div className="flex items-end">
            <label className="flex items-center gap-2 text-sm text-[var(--text)] !mb-2 whitespace-nowrap">
              <input type="checkbox" className="w-auto shrink-0" checked={form.use_synthetic} onChange={(e) => set('use_synthetic', e.target.checked)} />
              使用内置示例数据
            </label>
          </div>
          <div className="flex items-end">
            <label className="flex items-center gap-2 text-sm text-[var(--text)] !mb-2 whitespace-nowrap">
              <input type="checkbox" className="w-auto shrink-0" checked={!!form.demo_example_46} onChange={(e) => set('demo_example_46', e.target.checked)} />
              报告 4.6 固定间距演示
            </label>
          </div>
        </div>

        <div className="mt-4 flex flex-wrap gap-3 items-center">
          <button className="primary" disabled={loading} onClick={() => void run()}>
            {loading ? '研究进行中（含 Walk-forward）…' : '运行研究'}
          </button>
          <span className="text-xs text-[var(--muted)]">
            价格口径：前复权研究口径（研究估算）；扶摇 Key 仅从本地环境变量读取，不会写入结果目录。
          </span>
          {defaults && (
            <span className={`badge ${defaults.fuyao_key_configured ? 'ok' : 'warn'}`}>
              {defaults.fuyao_key_configured
                ? '扶摇 Key 已配置 · 默认使用真实数据'
                : '未配置扶摇 Key · 只能使用示例数据'}
            </span>
          )}
        </div>
        {error && <p className="mt-3 text-sm text-red-300">请求失败：{error}</p>}
      </section>

      {result && (
        <section className="card p-5 space-y-3">
          <h2 className="font-medium">研究状态</h2>
          <div className="flex flex-wrap gap-2">
            {result.is_synthetic && <span className="badge warn">示例／合成数据 · 不可当作真实结论</span>}
            {result.ok && !result.is_synthetic && result.data_source === 'fuyao' && (
              <span className="badge ok">扶摇真实数据</span>
            )}
            <span className="badge info">前复权研究口径</span>
            <span className="badge info">会计：{result.accounting_mode ?? 'research_estimate'}</span>
            {result.ok ? (
              <span className="badge ok">可行候选 {result.feasible_count}/{result.candidate_count}</span>
            ) : (
              <span className="badge danger">{result.error}</span>
            )}
            {result.walkforward?.ok && (
              <span className="badge info">
                WF 窗口 {result.walkforward.window_count} · 试验 {result.walkforward.trial_count}
              </span>
            )}
          </div>
          {result.warnings && result.warnings.length > 0 && (
            <ul className="text-sm text-amber-200/90 list-disc pl-5 space-y-1">
              {result.warnings.map((w) => (
                <li key={w}>{w}</li>
              ))}
            </ul>
          )}
          {result.issues && (
            <ul className="text-sm text-red-300 list-disc pl-5">
              {result.issues.map((w) => (
                <li key={w}>{w}</li>
              ))}
            </ul>
          )}
          {!result.ok && result.adjust_hints && (
            <div>
              <div className="text-sm text-[var(--muted)] mb-1">可调整方向（解释性，不会自动放宽风险）</div>
              <ul className="text-sm list-disc pl-5 space-y-1">
                {result.adjust_hints.map((h) => (
                  <li key={h}>{h}</li>
                ))}
              </ul>
            </div>
          )}
          {result.ok && result.research_id && (
            <p className="text-xs text-[var(--muted)]">research_id：{result.research_id} · {result.code_version}</p>
          )}
        </section>
      )}
    </div>
  )
}
